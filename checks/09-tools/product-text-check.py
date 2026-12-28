#!/usr/bin/env python3
"""product-text-check.py — on-screen text is written for the person reading it, not for the makers.

Agents put the words they use with each other on screens: "Stops at the cap." "A plan needs one
step." This check lists every sentence a change adds or edits, and reads each one with Vale (a
rule-based prose linter) and the shared rules in 02-shared-references/product-text. No model runs,
so the same text always gets the same answer. It is one of the review harness's checks
(02-shared-references/review-harness.json → checks.product-text).

It asks two questions, in this order. **Is it needed?** New supporting text (a helper under a field, a
description under a toggle, the body of an empty state) must name the one job it does for the reader,
or the check stops it. **Is it worded well?** Every new sentence is read with the wording rules.

A project opts in from its `.design-harness.json`:

    "product_text": {
      "paths": ["apps/web/src/**", "packages/contracts/src/**"],
      "exclude": ["**/api-notes.ts"],
      "banned": {"conversation": "chat"},
      "reader_words": ["commit"],
      "skip_inside": ["data-details"],
      "allow": [{"text": "Clone the worktree", "reason": "developer settings; the reader set up the repo"}],
      "supporting": {
        "names": ["helper", "description", "ListRow.meta"],
        "parts": ["FieldDescription"],
        "controls": ["TextField", "ToggleRow"],
        "jobs": "design/text-jobs.json"
      }
    }

  paths        folders that hold on-screen text (.ts .tsx .js .jsx .mjs .cjs .json)
  exclude      files in them to leave out; tests, stories, fixtures and .d.ts files always are
  banned       this project's own words to avoid, each with the word to use instead
  reader_words words the shared TradeWords rule stops that this project's readers do use themselves
  skip_inside  text in an element with one of these attributes, or under one of these keys, is not checked
  allow        exact sentences a person has kept, each with a reason of 10 or more characters
  supporting   turns on "is it needed?". names: the properties that hold supporting text, alone or as
               Component.property; parts: the components that do; controls: form controls, to spot a
               form where most of them carry an explanation; jobs: the file that names each text's job

The jobs file is a list. `without` says what goes wrong for the reader if the text is not there:

    [{"text": "32 characters, 0 to 9 and a to f.", "job": "format", "without": "They paste the wrong ID."}]

Only text the change adds or edits is checked. A sentence that was already in a touched file, or
that moved between touched files, is left alone. Errors block; warnings are shown.
In GitHub Actions the list is also written as a table on the run's summary page.

Usage:
  product-text-check.py [--repo DIR] [--base REF]   the change since REF (default: where this branch left main)
  product-text-check.py --all [--list FILE]         every sentence; --list writes the flagged ones as Markdown
  product-text-check.py --install                   install the two pinned tools it uses (Vale, TypeScript)
  product-text-check.py --self-test [--need-tools]  --need-tools fails, rather than skips, when they are missing

Exit codes: 0 pass · 1 errors found · 2 could not run. Stdlib only; Python 3.9+; needs Node.
"""

from __future__ import annotations

import argparse
import fnmatch
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Dict, List, NamedTuple, Optional, Tuple

sys.dont_write_bytecode = True

TOOLS = Path(__file__).resolve().parent
RULES = TOOLS.parent / "02-shared-references" / "product-text"
READER = TOOLS / "product-text-strings.cjs"
CONFIG = ".design-harness.json"
KEYS = {"paths", "exclude", "banned", "reader_words", "skip_inside", "allow", "supporting"}
SUPPORT_KEYS = {"names", "parts", "controls", "jobs"}
JOBS = {
    "consequence": "what happens that they can't undo or see",
    "limit": "a cost, a cap, or something that won't work",
    "format": "the shape of the answer",
    "next-step": "a way forward the button doesn't already give",
    "state": "something true now that the screen doesn't show",
    "term": "a word they may not know and need for this choice",
}
EXTENSIONS = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".json")
NEVER = re.compile(r"\.d\.[cm]?ts$|\.(test|spec|e2e|stories)\.|(^|/)(__tests__|__mocks__|tests?|fixtures?|node_modules|dist)/", re.I)
TIMEOUT_S = 300


class CannotRun(Exception):
    """Exit 2: a missing tool, a bad config or a failed program."""


class Text(NamedTuple):
    path: str
    line: int
    text: str


class Support(NamedTuple):
    """Supporting text, with the label it explains and the buttons beside it."""
    path: str
    line: int
    text: str
    part: str
    label: str
    actions: Tuple[str, ...]
    form: Optional[Tuple[str, int, int]]  # its form's name, controls, and controls with supporting text


class Finding(NamedTuple):
    level: str  # error or warning
    rule: str
    message: str


# --------------------------------------------------------------------------- config


def load_config(repo: Path) -> Optional[dict]:
    """The project's product_text block, or None when it has not opted in."""
    try:
        cfg = json.loads((repo / CONFIG).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise CannotRun(f"cannot read {CONFIG}: {exc}") from exc
    block = cfg.get("product_text") if isinstance(cfg, dict) else None
    if block is None:
        return None
    errs = config_errors(block)
    if errs:
        raise CannotRun(f"{CONFIG} product_text: " + "; ".join(errs))
    return block


def config_errors(b: object) -> List[str]:
    if not isinstance(b, dict):
        return ["must be an object"]
    errs = [f"unknown key {k!r}" for k in sorted(set(b) - KEYS)]

    def strings(key: str) -> bool:
        v = b.get(key, [])
        return isinstance(v, list) and all(isinstance(s, str) and s.strip() for s in v)

    if not b.get("paths"):
        errs.append("paths must name at least one folder")
    errs += [f"{k} must be a list of text values" for k in ("paths", "exclude", "reader_words", "skip_inside") if not strings(k)]
    banned = b.get("banned", {})
    if not isinstance(banned, dict) or not all(k.strip() and isinstance(v, str) and v.strip() for k, v in banned.items()):
        errs.append("banned must map each word to the word to use instead")
    allow = b.get("allow", [])
    if not isinstance(allow, list) or not all(
            isinstance(a, dict) and isinstance(a.get("text"), str) and len(str(a.get("reason") or "").strip()) >= 10
            for a in allow):
        errs.append("each allow entry needs text and a reason of 10 or more characters")
    sup = b.get("supporting")
    if sup is not None:
        if not isinstance(sup, dict):
            return errs + ["supporting must be an object"]
        errs += [f"unknown key supporting.{k}" for k in sorted(set(sup) - SUPPORT_KEYS)]
        for k in ("names", "parts", "controls"):
            v = sup.get(k, [])
            if not isinstance(v, list) or not all(isinstance(s, str) and s.strip() for s in v):
                errs.append(f"supporting.{k} must be a list of names")
        if not sup.get("names") and not sup.get("parts"):
            errs.append("supporting needs names or parts")
        if not isinstance(sup.get("jobs"), str) or not sup["jobs"].strip():
            errs.append("supporting.jobs must name the file that holds each text's job")
    return errs


def load_jobs(repo: Path, cfg: dict) -> Dict[str, dict]:
    """The job each supporting text does, by text. A missing file means that none is named yet."""
    name = cfg["supporting"]["jobs"]
    try:
        rows = json.loads((repo / name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise CannotRun(f"cannot read {name}: {exc}") from exc
    if not isinstance(rows, list):
        raise CannotRun(f"{name} must be a list")
    out: Dict[str, dict] = {}
    for i, row in enumerate(rows, 1):
        if not (isinstance(row, dict) and isinstance(row.get("text"), str) and row["text"].strip()):
            raise CannotRun(f"{name}: entry {i} needs text")
        if row.get("job") not in JOBS:
            raise CannotRun(f"{name}: entry {i} needs a job, one of: {', '.join(JOBS)}")
        if not isinstance(row.get("without"), str) or len(row["without"].strip()) < 10:
            raise CannotRun(f"{name}: entry {i} needs `without`: what goes wrong for the reader if the text is not there")
        out[" ".join(row["text"].split())] = row
    return out


def matches(path: str, globs: List[str]) -> bool:
    # fnmatch's * crosses slashes, so `src/**` and `src` both cover a whole tree.
    return any(fnmatch.fnmatchcase(path, g) or fnmatch.fnmatchcase(path, g.rstrip("/") + "/*") for g in globs)


def in_scope(path: str, cfg: dict) -> bool:
    return (path.lower().endswith(EXTENSIONS) and not NEVER.search(path)
            and matches(path, cfg["paths"]) and not matches(path, cfg.get("exclude", [])))


# --------------------------------------------------------------------------- git


def git(repo: Path, *args: str, check: bool = True) -> Optional[str]:
    p = subprocess.run(["git", *args], cwd=repo, capture_output=True, timeout=TIMEOUT_S)
    if p.returncode != 0:
        if check:
            raise CannotRun(f"git {args[0]}: {p.stderr.decode('utf-8', 'replace').strip()}")
        return None
    return p.stdout.decode("utf-8", "replace")


def find_base(repo: Path, base: Optional[str]) -> str:
    """The commit to compare with: where this work left BASE, or left the default branch."""
    for ref in [base] if base else ["origin/HEAD", "origin/main", "origin/master", "main", "master"]:
        if git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False):
            left = git(repo, "merge-base", ref, "HEAD", check=False)
            return (left or ref).strip()
    raise CannotRun(f"no commit to compare with ({base or 'no main branch found'}); pass --base")


def touched(repo: Path, base: str) -> List[str]:
    """Every file that differs from BASE, edits not yet committed and new files included."""
    # --no-renames: a renamed file is listed under both names, so its old text is still found.
    names = (git(repo, "diff", "--name-only", "--no-renames", "-z", base) or "").split("\0")
    names += (git(repo, "ls-files", "--others", "--exclude-standard", "-z") or "").split("\0")
    return sorted({n for n in names if n})


# --------------------------------------------------------------------------- tools


def harness():
    spec = importlib.util.spec_from_file_location("review_harness_pt", TOOLS / "review-harness.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


def find_tools(install: bool = False, names: Tuple[str, ...] = ("vale", "typescript")) -> Dict[str, Path]:
    rh = harness()
    m, plat = rh.load_manifest(), rh.platform_key()
    if plat is None:
        raise CannotRun("no pinned Vale build for this computer")
    out: Dict[str, Path] = {}
    for name in names:
        t = m["tools"][name]
        try:
            b = rh.install_tool(name, t, plat) if install else rh.installed_bin(name, t, plat)
        except (rh.HarnessError, OSError) as exc:
            raise CannotRun(str(exc)) from exc
        if b is None:
            raise CannotRun(f"{name} is not installed; run `product-text-check.py --install`")
        out[name] = b
    if "typescript" not in names:
        return out
    node = shutil.which("node")
    if not node:
        raise CannotRun("Node is not installed; the text reader needs it")
    out["node"] = Path(node)
    return out


def read_files(files: List[Tuple[str, str]], cfg: dict, tools: Dict[str, Path]) -> Tuple[List[Text], List[Support]]:
    """All on-screen text in these files, and which of it is supporting text."""
    if not files:
        return [], []
    data = {"files": [{"path": p, "source": s} for p, s in files], "skip_inside": cfg.get("skip_inside", []),
            "supporting": cfg.get("supporting", {})}
    p = subprocess.run([str(tools["node"]), str(READER), str(tools["typescript"])], input=json.dumps(data).encode("utf-8"),
                       capture_output=True, timeout=TIMEOUT_S)
    if p.returncode != 0:
        raise CannotRun("the text reader failed: " + p.stderr.decode("utf-8", "replace").strip()[-400:])
    got = json.loads(p.stdout.decode("utf-8"))
    return ([Text(r["path"], r["line"], r["text"]) for r in got["texts"]],
            [Support(r["path"], r["line"], r["text"], r["part"], r["label"], tuple(r["actions"]),
                     tuple(r["form"]) if r["form"] else None) for r in got["supporting"]])


def read_texts(files: List[Tuple[str, str]], cfg: dict, tools: Dict[str, Path]) -> List[Text]:
    return read_files(files, cfg, tools)[0]


def banned_rule(banned: Dict[str, str]) -> str:
    """A Vale rule from the project's word list. JSON strings are valid YAML, so nothing can break out."""
    def pattern(word: str) -> str:
        return re.sub(r"([^\w\s])", r"\\\1", " ".join(word.split())) + "(?:e?s)?"

    swap = "".join(f"  {json.dumps(pattern(w))}: {json.dumps(use)}\n" for w, use in sorted(banned.items()))
    return ('extends: substitution\nmessage: "Say \'%s\' instead of \'%s\'. This project\'s word list asks for it."\n'
            "level: error\nignorecase: true\nswap:\n" + swap)


def judge(texts: List[str], cfg: dict, tools: Dict[str, Path], supporting: bool = False) -> Dict[str, List[Finding]]:
    """What Vale finds in each sentence. Each one is its own paragraph, so a rule never reads across two.
    supporting=True asks the other question, "is it needed?", with the rules made for supporting text."""
    if not texts:
        return {}
    allowed = {" ".join(a["text"].split()) for a in cfg.get("allow", [])}
    known = {w.lower() for w in cfg.get("reader_words", [])}
    known |= {w + "s" for w in known}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        shutil.copytree(RULES / "styles", tmp / "styles")
        styles = ["Supporting"] if supporting else ["ProductText", "Microcopy"]
        if not supporting and cfg.get("banned"):
            (tmp / "styles" / "Project").mkdir()
            (tmp / "styles" / "Project" / "Banned.yml").write_text(banned_rule(cfg["banned"]), encoding="utf-8")
            styles.append("Project")
        (tmp / "vale.ini").write_text("StylesPath = styles\nMinAlertLevel = warning\n[formats]\nuic = txt\n[*.uic]\n"
                                      f"BasedOnStyles = {', '.join(styles)}\n", encoding="utf-8")
        (tmp / "text.uic").write_bytes(("\n\n".join(texts) + "\n").encode("utf-8"))
        p = subprocess.run([str(tools["vale"]), "--no-global", "--config", "vale.ini", "--output", "JSON", "text.uic"],
                           cwd=tmp, capture_output=True, timeout=TIMEOUT_S)
    try:
        if p.returncode not in (0, 1):
            raise ValueError
        alerts = [a for group in json.loads(p.stdout.decode("utf-8") or "{}").values() for a in group]
    except (ValueError, AttributeError) as exc:
        raise CannotRun("Vale failed: " + (p.stdout + p.stderr).decode("utf-8", "replace").strip()[-400:]) from exc
    found: Dict[str, List[Finding]] = {}
    for a in sorted(alerts, key=lambda a: (a["Line"], a["Span"], a["Check"])):
        text = texts[(a["Line"] - 1) // 2]
        if text not in allowed and not (a["Check"] == "ProductText.TradeWords" and a["Match"].lower() in known):
            found.setdefault(text, []).append(Finding(a["Severity"], a["Check"], a["Message"]))
    return found


def beside(s: Support) -> List[Finding]:
    """What only shows when the text is read together with its label, its buttons and its form."""
    out: List[Finding] = []
    for action in s.actions:
        if " " in action and re.search(r"\b" + re.escape(action) + r"\b", s.text, re.I):
            out.append(Finding("warning", "Supporting.SaysTheButton", f"The button already says '{action}'."))
            break
    if re.match(r"discard\b", s.label, re.I) and re.search(r"\b(lost|kept|saved)\b", s.text, re.I):
        out.append(Finding("warning", "Supporting.Discard", "'Discard' already says that the changes go."))
    if s.form and s.form[1] >= 3 and s.form[2] * 2 > s.form[1]:
        out.append(Finding("warning", "Supporting.Crowded",
                           f"{s.form[2]} of {s.form[1]} controls in {s.form[0]} are explained. Clearer labels may need less."))
    return out


def question(supports: List[Support], jobs: Optional[Dict[str, dict]], cfg: dict, tools: Dict[str, Path]) -> Dict[Support, List[Finding]]:
    """Is each supporting text needed? jobs None = old text, where a missing job is not held against it."""
    if not supports:
        return {}
    allowed = {" ".join(a["text"].split()) for a in cfg.get("allow", [])}
    words = judge(list(dict.fromkeys(s.text for s in supports)), cfg, tools, supporting=True)
    found: Dict[Support, List[Finding]] = {}
    for s in supports:
        if s.text in allowed:
            continue
        notes = words.get(s.text, []) + beside(s)
        if jobs is not None and s.text not in jobs:
            notes.insert(0, Finding("error", "Supporting.NoJob", "Is this needed? Remove it, or name its job."))
        if notes:
            found[s] = notes
    return found


# --------------------------------------------------------------------------- check


def collect(repo: Path, cfg: dict, base: Optional[str], tools: Dict[str, Path]) -> Tuple[List[Text], List[Support]]:
    """The sentences to check, once each, and the supporting text among them. base None = every sentence in the project."""
    def now(names: List[str]) -> Tuple[List[Text], List[Support]]:
        files = [(n, (repo / n).read_text(encoding="utf-8", errors="replace")) for n in names if (repo / n).is_file()]
        return read_files(files, cfg, tools)

    old: set = set()
    old_support: set = set()
    if base is None:
        names = (git(repo, "ls-files", "--cached", "--others", "--exclude-standard", "-z") or "").split("\0")
        texts, supports = now(sorted({n for n in names if n and in_scope(n, cfg)}))
    else:
        names = [n for n in touched(repo, base) if in_scope(n, cfg)]
        before = [(n, git(repo, "show", f"{base}:{n}", check=False)) for n in names]
        was, was_support = read_files([(n, s) for n, s in before if s is not None], cfg, tools)
        old, old_support = {t.text for t in was}, {s.text for s in was_support}
        texts, supports = now(names)
    seen: set = set()
    seen_support: set = set()
    return ([t for t in texts if t.text not in old and not (t.text in seen or seen.add(t.text))],
            [s for s in supports if s.text not in old_support and not (s.text in seen_support or seen_support.add(s.text))])


def cell(s: str) -> str:
    """Text made safe for one cell of a Markdown table."""
    s = s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\`*_\[\]|~@#])", r"\\\1", s)


def table(texts: List[Text], found: Dict[str, List[Finding]]) -> str:
    rows = ["| Text | Where | What the check says |", "|---|---|---|"]
    for t in texts:
        notes = "<br>".join(("**Fix:** " if f.level == "error" else "Look: ") + cell(f.message) for f in found.get(t.text, []))
        rows.append(f"| {cell(t.text)} | {cell(t.path)}:{t.line} | {notes} |")
    return "\n".join(rows) + "\n"


def support_table(supports: List[Support], asked: Dict[Support, List[Finding]], jobs: Dict[str, dict]) -> str:
    rows = ["| Supporting text | Sits with | Its job | Without it | What the check says |", "|---|---|---|---|---|"]
    for s in supports:
        job = jobs.get(s.text, {})
        notes = "<br>".join(("**Fix:** " if f.level == "error" else "Look: ") + cell(f.message) for f in asked.get(s, []))
        rows.append(f"| {cell(s.text)} | {cell(s.label or s.part)} | {cell(job.get('job', '')) or 'None named'} | "
                    f"{cell(job.get('without', ''))} | {notes} |")
    return "\n".join(rows) + "\n"


def lines(notes: List[Finding], out) -> None:
    for f in notes:
        print(f"      {'fix' if f.level == 'error' else 'look'}: {f.message} [{f.rule}]", file=out)


def is_error(notes: List[Finding]) -> bool:
    return any(f.level == "error" for f in notes)


def report(texts: List[Text], found: Dict[str, List[Finding]], out, supports: List[Support] = [],
           asked: Dict[Support, List[Finding]] = {}, jobs: Dict[str, dict] = {}, jobs_file: str = "") -> int:
    errors, unnamed = sum(map(is_error, found.values())), sum(map(is_error, asked.values()))
    if supports:
        print("  1. Is it needed? Supporting text:", file=out)
        for s in supports:
            job = f"  job: {jobs[s.text]['job']}" if s.text in jobs else ""
            print(f"  {s.path}:{s.line}  “{s.text}”  with “{s.label or s.part}”{job}", file=out)
            lines(asked.get(s, []), out)
        if unnamed:
            print("  Removing it is the usual fix. If the reader would fail or choose wrong without it, add it to", file=out)
            print(f'  {jobs_file} as {{"text", "job", "without"}}. The jobs:', file=out)
            for job, what in JOBS.items():
                print(f"      {job}: {what}", file=out)
        print("  2. Is it worded well? All text:", file=out)
    for t in texts:
        print(f"  {t.path}:{t.line}  “{t.text}”", file=out)
        lines(found.get(t.text, []), out)
    if errors:
        print("  Reword each `fix` line for the person reading the screen. To keep a sentence as it is, add it to", file=out)
        print(f"  product_text.allow in {CONFIG} with a reason.", file=out)
    fail = errors or unnamed
    needed = f"{unnamed} of {len(supports)} supporting text(s) with no job named, " if supports else ""
    print(f"product-text: {'FAIL' if fail else 'pass'} ({needed}{len(texts)} sentence(s), {errors} to reword, "
          f"{len(found) - errors} to look at)", file=out)
    return 1 if fail else 0


def check(repo: Path, base: Optional[str], everything: bool = False, list_to: Optional[str] = None, out=None) -> int:
    out = out or sys.stdout
    cfg = load_config(repo)
    if cfg is None:
        print(f"product-text: pass (no `product_text` block in {CONFIG})", file=out)
        return 0
    jobs = load_jobs(repo, cfg) if "supporting" in cfg else {}
    start = None if everything else find_base(repo, base)
    if start and not any(in_scope(n, cfg) for n in touched(repo, start)):
        print("product-text: pass (no file with on-screen text in the change)", file=out)
        return 0
    tools = find_tools()
    texts, supports = collect(repo, cfg, start, tools)
    found = judge([t.text for t in texts], cfg, tools)
    asked = question(supports, None if everything else jobs, cfg, tools)
    if everything:
        gone = sorted(set(jobs) - {s.text for s in supports})
        supports = [s for s in supports if s in asked]
    if list_to:
        flagged = [t for t in texts if t.text in found]
        needed = ("## Is it needed?\n\nSupporting text that may only repeat what the screen already shows.\n\n"
                  + support_table(supports, asked, jobs) + "\n## Is it worded well?\n\n") if supports else ""
        Path(list_to).write_text(
            "# On-screen text to reword\n\nWritten by the workspace's `product-text-check.py --all --list`. Do not edit it by "
            "hand: fix the text, then write it again.\nNothing here blocks a change. A line is checked when its text is next edited.\n\n"
            + needed + f"{len(flagged)} of {len(texts)} sentences.\n\n" + table(flagged, found), encoding="utf-8")
        print(f"product-text: wrote {len(flagged)} of {len(texts)} sentence(s) to {list_to}", file=out)
        return 0
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary and texts and not everything:
        with open(summary, "a", encoding="utf-8") as f:
            if supports:
                f.write("## New supporting text: could any of it go?\n\nCover each one and read the screen without it. "
                        "Is the job real?\n\n" + support_table(supports, asked, jobs) + "\n")
            f.write("## New and changed text on screen\n\nRead each one as the person using the app.\n\n" + table(texts, found) + "\n")
    code = report([t for t in texts if t.text in found] if everything else texts, found, out, supports, asked, jobs,
                  cfg.get("supporting", {}).get("jobs", ""))
    if everything and gone:
        print("  No longer on screen, so remove from the jobs file: " + "; ".join(f"“{g}”" for g in gone), file=out)
    return code


# --------------------------------------------------------------------------- self-test


def _self_test(need_tools: bool) -> int:
    import io

    fails: List[str] = []

    def ok(cond: bool, what: str) -> None:
        print(f"  {'✓' if cond else '✗'} {what}")
        if not cond:
            fails.append(what)

    good = {"paths": ["src/**"], "banned": {"conversation": "chat"}}
    ok(config_errors(good) == [], "a plain config is valid")
    ok(len(config_errors({"path": ["src"]})) == 2, "a misspelled key and missing paths are both named")
    ok(bool(config_errors(dict(good, allow=[{"text": "Clone the worktree", "reason": "ok"}]))), "allow needs a real reason")
    ok(bool(config_errors(dict(good, banned=["repo"]))), "banned words need a replacement")
    ok(len(config_errors(dict(good, supporting={"name": ["helper"]}))) == 3, "a wrong `supporting` block names each problem")
    ok(in_scope("src/a/b.tsx", good) and not in_scope("src/a.test.tsx", good) and not in_scope("src/types.d.ts", good)
       and not in_scope("api/a.ts", good) and not in_scope("src/a.css", good), "only app text files are read, never tests or types")
    ok(not in_scope("src/x/a.ts", dict(good, exclude=["src/x"])), "excluded folders are left out")
    ok(cell("a | <b> `c`") == "a \\| &lt;b&gt; \\`c\\`", "table cells cannot break the table")

    try:
        tools = find_tools()
    except CannotRun as exc:
        print(f"  {'✗' if need_tools else '-'} rules and reader not tested: {exc}")
        print(f"product-text-check self-test: {'FAIL' if fails or need_tools else 'ok, tools skipped'} ({len(fails)} failing)")
        return 1 if fails or need_tools else 0

    p = subprocess.run([str(tools["vale"]), "test", "--coverage", "styles"], cwd=RULES, capture_output=True, timeout=TIMEOUT_S)
    ok(p.returncode == 0, "every shared rule passes its saved examples")
    if p.returncode:
        print((p.stdout + p.stderr).decode("utf-8", "replace"))

    src = '''import x from "Some module path";
const HINT = "Stops at the cap.";
const sql = `SELECT id FROM tasks`;
const row = { term: "Done", behind: "The merge queue" };
const n = z.string().describe("The repo to use.");
type T = "Not a sentence";
export const A = ({ limit, on }) => (
  <Row className="Flex wide" label="Repos" title={on ? "Pick a day" : "Off"}>
    Spend stops at {limit}.
    <p data-details>Merge the payload</p>
    <p>{"You check the plan."}</p>
  </Row>
);
'''
    got = [(t.line, t.text) for t in read_texts([("src/a.tsx", src)], {"skip_inside": ["data-details", "behind"]}, tools)]
    ok(got == [(2, "Stops at the cap."), (8, "Repos"), (8, "Pick a day"), (8, "Off"), (9, "Spend stops at {…}."),
               (11, "You check the plan.")], "the reader lists on-screen text only, with its line")
    ok([t.text for t in read_texts([("en.json", '{"Save": {"hint": "Saved to your repo"}, "id": "x-1"}')], {}, tools)]
       == ["Saved to your repo"], "a JSON word file gives its values, not its keys")

    kinds = {"names": ["helper", "body", "Row.meta"], "parts": ["Hint"], "controls": ["Field"], "jobs": "jobs.json"}
    form = '''const NOTE = "Used on every page.";
export function Form({ on, n }) {
  return (<>
    <Field label="Cap" helper="Two to nine." />
    <Field label="Name" helper={on ? NOTE : `Up to ${n} letters`} />
    <Field label="Colour"><span>Pick one</span><Hint>Shown <b>beside</b> it</Hint></Field>
    <Field label="Size" />
    <Row title="Plan" meta="Two words" /><Other title="Team" meta="Not listed" />
    <Empty title="Nothing yet" body="Try again later." actionLabel="Try again" />
  </>);
}
const words = { title: "Offline", body: "Changes wait." };
'''
    sup = read_files([("src/f.tsx", form)], {"supporting": kinds}, tools)[1]
    ok([(s.part, s.label, s.text) for s in sup] == [
        ("Field.helper", "Cap", "Two to nine."), ("Field.helper", "Name", "Used on every page."),
        ("Field.helper", "Name", "Up to {…} letters"), ("Hint", "Colour", "Shown beside it"), ("Row.meta", "Plan", "Two words"),
        ("Empty.body", "Nothing yet", "Try again later."), ("body", "Offline", "Changes wait.")],
       "supporting text is found with its label: properties, components, choices and constants")
    ok([f.rule for f in beside(sup[0])] == ["Supporting.Crowded"] and sup[0].form == ("Form", 4, 3), "a form where most controls are explained is shown")
    ok([f.rule for f in beside(sup[5])] == ["Supporting.SaysTheButton"], "text that repeats its button is shown")
    ok(read_files([("src/f.tsx", form)], {}, tools)[1] == [], "a project without `supporting` is not asked")

    ok(set(judge(["Pull request", "Pick a repo.", "Opens a pull request when it finishes.", "A task needs one repo."], {}, tools))
       == {"Opens a pull request when it finishes.", "A task needs one repo."}, "\"repo\" and \"pull request\" are fine; a badly built sentence around them is not")
    found = judge(["Start a conversation.", "Clone the worktree", "Open the chat."],
                  dict(good, allow=[{"text": "Clone the worktree", "reason": "developer screen"}]), tools)
    ok(set(judge(["Needs your OK", "Runs", "Opens in a new tab", "Stops there."], {}, tools)) == {"Opens in a new tab", "Stops there."},
       "a rule never reads on into the next sentence, so a short label is left alone")
    ok(set(judge(["Two commits", "One worktree"], dict(good, reader_words=["commit"]), tools)) == {"One worktree"},
       "a project can say its readers use a word")
    ok([f.message[:12] for f in found.get("Start a conversation.", [])] == ["Say 'chat' i"], "a project's banned word names the one to use")
    ok(set(found) == {"Start a conversation."}, "an allowed sentence and a clean one are left alone")

    with tempfile.TemporaryDirectory() as td:
        repo = Path(td)
        (repo / "src").mkdir()

        def commit(msg: str) -> None:
            git(repo, "add", "-A")
            git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", msg)

        def run() -> Tuple[int, str]:
            buf = io.StringIO()
            return check(repo, "main", out=buf), buf.getvalue()

        saved = os.environ.pop("GITHUB_STEP_SUMMARY", None)
        git(repo, "init", "-q", "-b", "main")
        (repo / "src" / "a.ts").write_text('export const a = "Stops at the cap.";\n', encoding="utf-8")
        commit("base")
        git(repo, "checkout", "-q", "-b", "work")
        ok(run()[0] == 0, "a project that has not opted in passes")
        (repo / CONFIG).write_text(json.dumps({"product_text": good}), encoding="utf-8")
        (repo / "src" / "a.ts").rename(repo / "src" / "b.ts")
        code, text = run()
        ok(code == 0 and "0 sentence(s)" in text, "old text that only moved to another file is left alone")
        (repo / "src" / "b.ts").write_text('export const a = "Stops at the cap.";\nexport const b = "Runs every morning.";\n', encoding="utf-8")
        code, text = run()
        ok(code == 1 and "b.ts:2" in text and "the cap" not in text, "a new sentence is checked before it is committed")
        commit("work")
        os.environ["GITHUB_STEP_SUMMARY"] = str(repo / "summary.md")
        ok(run() == (code, text) and run() == (code, text), "the same text gets the same answer every time")
        ok("| Runs every morning. | src/b.ts:2 | **Fix:**" in (repo / "summary.md").read_text(encoding="utf-8"),
           "the changed text is written as a table on the summary page")
        os.environ.pop("GITHUB_STEP_SUMMARY")

        # The first question: is it needed?
        (repo / CONFIG).write_text(json.dumps({"product_text": dict(good, supporting=kinds)}), encoding="utf-8")
        screen = repo / "src" / "s.tsx"
        screen.write_text('export const A = () => <Field label="Code" helper="Old words here." />;\n', encoding="utf-8")
        commit("a screen")
        git(repo, "branch", "-f", "main")
        screen.write_text(screen.read_text(encoding="utf-8")
                          + 'export const B = () => <Field label="Pin" helper="Four digits, from your card." />;\n', encoding="utf-8")
        code, text = run()
        ok(code == 1 and "Supporting.NoJob" in text and "Old words" not in text, "new supporting text with no job is stopped; old text is left alone")
        row = {"text": "Four digits, from your card.", "job": "format", "without": "They type the long card number."}
        (repo / "jobs.json").write_text(json.dumps([row]), encoding="utf-8")
        code, text = run()
        ok(code == 0 and "job: format" in text, "naming the job lets it through")
        (repo / "jobs.json").write_text(json.dumps([dict(row, job="helpful")]), encoding="utf-8")
        try:
            run()
            ok(False, "a made-up job is refused")
        except CannotRun as exc:
            ok("one of: consequence" in str(exc), "a made-up job is refused")
        if saved is not None:
            os.environ["GITHUB_STEP_SUMMARY"] = saved
    print(f"product-text-check self-test: {'FAIL' if fails else 'ok'} ({len(fails)} failing)")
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
            find_tools(install=True)
            print("product-text: Vale and the TypeScript parser are installed")
            return 0
        if a.list and not a.all:
            ap.error("--list needs --all")
        return check(Path(a.repo).resolve(), a.base, a.all, a.list)
    except (CannotRun, OSError, subprocess.TimeoutExpired) as exc:
        print(f"product-text: could not run ({exc})")
        return 2


if __name__ == "__main__":
    sys.exit(main())
