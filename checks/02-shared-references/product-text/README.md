---
title: Product text rules
status: canonical
date: 2026-12-27
tags: [review-harness, content-design, ui-text, vale]
links:
  - "[[security-harness-guide]]"
  - "[[20-content-operating-model]]"
---

# Product text rules

**What this is.** A check that stops the words agents use with each other from reaching a screen.
"Stops at the cap." made sense to the agent that built the cap. It tells a reader nothing.

It asks two questions, in this order:

1. **Is it needed?** New supporting text must name the job it does for the reader.
2. **Is it worded well?** Every new sentence is read with the wording rules.

The check lists every sentence a change adds or edits. It reads each one with
[Vale](https://vale.sh), a free linter for prose, and the rules in this folder. No model runs, so
the same text always gets the same answer.

## Is it needed?

Supporting text explains other text: a helper under a field, a description under a toggle, the body
of an empty state. The default is none. Each new one does one of these jobs, or it goes:

| Job | The reader needs to know | Example |
|---|---|---|
| `consequence` | What happens that they can't undo or see | "It stops running. What its runs made stays." |
| `limit` | A cost, a cap, or something that won't work | "Tasks won't use it while this is on." |
| `format` | The shape of the answer | "32 characters, 0 to 9 and a to f." |
| `next-step` | A way forward the button doesn't already give | "To reconnect, sign in again on the other computer." |
| `state` | Something true now that the screen doesn't show | "Your draft is saved." |
| `term` | A word they may not know and need for this choice | "For a server on your LAN or Tailscale." |

A maker's reason, a tour of the screen, and reassurance nobody asked for are not jobs.

**What stops a change.** New supporting text that is not in the project's jobs file. **What the check
can't tell** is whether the job is real. The pull request's summary shows each text beside its label,
its job, and what the reader would get wrong without it, so a person can judge.

These are shown and never block:

| Rule | Shows | Example |
|---|---|---|
| `Tour` | Text that describes the screen | "New ones show here." |
| `Obvious` | What the control already says by being there | "Choose where the report goes." |
| `SaysTheButton` | Text that repeats the button beside it | "Try again later." above "Try again" |
| `Discard` | "Discard changes?" explained again | "Your changes will be lost." |
| `Crowded` | A form where most controls are explained | 5 of 8 fields have a helper |

## Is it worded well?

| Rule | Stops | Example | Blocks? |
|---|---|---|---|
| `Narration` | Telling readers what they do | "You check the plan before it starts." | Yes |
| `NoSubject` | A sentence that starts at its verb | "Stops at the cap." | Yes |
| `RuleVoice` | The system's own rule, read aloud | "A plan needs one step." | Yes |
| `Clipped` | A sentence with its noun cut off | "Each keeps its repo and notes." | Yes |
| `BareNone` | An empty result that says only "none" | "No match." | Yes |
| `TradeWords` | The makers' words | "Before anything lands" | Yes |
| `Project.Banned` | The project's own list | Set by each project | Yes |
| `LoosePointer` | "It" or "they" with nothing named yet | "Start it when it looks right" | No, shown |
| `Microcopy` | Common interface habits, such as "Click to open" | From an outside set (below) | No, shown |

Each rule file holds its own examples. Change a rule and its examples together.

**What it misses.** The rules read words, not meaning. "The plan, questions and changes stay with
this chat." passes them. The first question catches it, because it has to name a job.

## Turn it on in a project

1. Add a `product_text` block to the project's `.design-harness.json`. The settings are listed at
   the top of [product-text-check.py](../../09-tools/product-text-check.py). `paths` is the only one it needs.
2. Point the project's review workflow at a published commit that has this check:
   `review-harness.py wire <project folder> --write`.

To ask "is it needed?" as well, add `supporting`. It names the properties and components that hold
supporting text in the project's design system, and the file that lists the jobs. Text built another
way, or a constant kept in another file, only gets the wording rules.

It reads TypeScript, JavaScript, and JSON word files. Other languages need a reader first.

## Run it

Once on each computer, install the two pinned tools. Then run the check inside a project:

```
python3 09-tools/product-text-check.py --install
python3 09-tools/product-text-check.py --repo <project folder>
```

On a pull request it runs by itself, and the table of sentences is on the check's summary page.

## When supporting text has no job

1. **Remove it.** Cover it and read the screen. If nothing is lost, it can go.
2. **Fix the label or the button instead.** A clearer label often does the work.
3. **Name its job** in the jobs file. Say what the reader would get wrong without it:

```json
[{"text": "32 characters, 0 to 9 and a to f.", "job": "format", "without": "They paste the wrong ID."}]
```

`--all` lists the entries whose text is no longer on screen, so they can be removed.

## When it stops a sentence

1. **Reword it.** Say what happens to the reader, or what they can do next.
2. **The readers do use that word.** Add it to `reader_words`, for example "commit" in a tool
   for programmers. "Repo" and "pull request" are always fine when they name a real one.
3. **The sentence is right as it is.** Add it to `allow` with a reason. A person decides this.

Do not apply Vale's automatic fixes without reading them. In testing they put a product's name in
lower case.

## Guides and documentation

A guide explains things on purpose, so it gets a different question: does this help someone use the
component today? [product-docs-check.py](../../09-tools/product-docs-check.py) reads the Markdown a
change adds. **It only warns.** Some history is worth keeping, and a person decides.

| Rule | Shows | Example |
|---|---|---|
| `History` | What changed, and when | "Since 1.1 the theme is generic." |
| `TeamNotes` | References only the makers can look up | "The families come from framework 09." |
| `MissingParts` | A component that never says when to use it, when not to, or how it works for everyone | A new "Tag" section with only a style note |
| `Ease` | Words that call a step easy | "Simply pass a label." |

A table row that opens with a date is a log entry, so it is left alone. Leave changelogs and
migration guides out of `paths`: history belongs there.

To turn it on, add a `product_docs` block to the project's `.design-harness.json` (the settings are at
the top of the script). Then run the `product-docs` action from a pinned `snds/app-updates` commit in the
project's CI, after a checkout with `fetch-depth: 0`.

## Where the outside rules come from

`styles/Microcopy` and `styles/config/views/I18n.yml` are copied unchanged from
[jdkato/microcopy](https://github.com/jdkato/microcopy) at commit
`f3590535b865c8ee9f7dbb54ff1a23e419afd2f1`, under the MIT license kept beside them.
